// 選んだ番号は掲示の下書きへ書き、ボタンはその状態を映す。
import { answerText, nextQuestion, noteTooLong, pickOption, unanswered } from "/ui/core/askq.js";
import { optionLabel } from "/ui/core/activity.js";
import { el } from "/ui/hud/shell.js";

export function createQuestionPicker({ T, questions, entry, agent, key, delivery, isCurrent, onAnswered, refresh }) {
  const root = el("div", "app-askq");
  const note = el("textarea", "askq-note");
  const label = el("label", "askq-note-label", T("askq_note"));
  note.rows = 2;
  note.value = entry.draft.note;
  note.setAttribute("aria-keyshortcuts", "w");
  label.append(note);
  const send = el("button", "askq-send", T("app_send"));
  send.type = "button";
  const status = el("span", "askq-status");
  status.setAttribute("role", "status");
  const foot = el("div", "askq-foot");
  foot.append(send, status);
  let composing = false;

  const groups = questions.map((question, index) => {
    const section = el("div", "askq-question");
    section.tabIndex = -1;
    const title = `${index + 1}. ${question.q}`;
    section.setAttribute("role", "group");
    section.setAttribute("aria-label", title);
    section.addEventListener("focusin", () => {
      if (entry.draft.current === index || entry.busy || !isCurrent()) return;
      entry.draft.current = index;
      paint();
    });
    section.append(el("h3", "askq-title", title));
    if (question.multi) section.append(el("p", "askq-help", T("askq_multi")));
    const options = el("div", "askq-options");
    const buttons = question.options.map((raw, i) => {
      const shown = optionLabel(raw);
      const button = el("button", "askq-option");
      button.type = "button";
      const cap = el("kbd", "app-keycap", String(i + 1));
      cap.setAttribute("aria-hidden", "true");
      button.append(cap, el("span", "", shown.label || raw));
      if (shown.rec) button.append(el("span", "askq-rec", T("app_recommended")));
      button.addEventListener("click", () => choose(index, i));
      options.append(button);
      return button;
    });
    section.append(options);
    root.append(section);
    return { section, buttons };
  });
  root.append(label, foot);

  function paint() {
    const { current, picks } = entry.draft;
    groups.forEach(({ section, buttons }, i) => {
      const active = i === current;
      if (active) section.setAttribute("aria-current", "step");
      else section.removeAttribute("aria-current");
      buttons.forEach((b, j) => {
        b.setAttribute("aria-pressed", String(picks[i].includes(j)));
        if (active) b.setAttribute("aria-keyshortcuts", String(j + 1));
        else b.removeAttribute("aria-keyshortcuts");
        b.disabled = entry.busy;
      });
    });
    const left = unanswered(picks), tooLong = noteTooLong(entry.draft.note);
    send.disabled = entry.busy || left > 0 || tooLong;
    note.readOnly = entry.busy;
    note.setAttribute("aria-invalid", String(tooLong));
    status.textContent = tooLong ? T("askq_note_limit") : left ? T("askq_left", left) : "";
  }

  const target = () => groups[entry.draft.current]?.section || (send.disabled ? note : send);
  function choose(index, option) {
    if (entry.busy || !isCurrent()) return;
    const draft = pickOption(questions, entry.draft, index, option);
    if (draft === entry.draft) return;
    entry.draft = draft;
    paint();
    if (!questions[index].multi) target().focus();
  }
  note.addEventListener("input", () => {
    entry.draft.note = note.value;
    paint();
  });
  note.addEventListener("compositionstart", () => { composing = true; });
  note.addEventListener("compositionend", () => { composing = false; });

  send.addEventListener("click", async () => {
    const { picks, note: extra } = entry.draft;
    if (entry.busy || unanswered(picks) || noteTooLong(extra) || !isCurrent()) return;
    const { text, cut } = answerText(questions, picks, extra, agent.ask.askId);
    if (text === null) { status.textContent = T("askq_answer_limit"); return; }
    entry.busy = true;
    paint();
    try {
      if (await delivery.send(agent.session, agent.name, text, key, agent.ask.askId)) {
        if (cut) delivery.showToast(T("askq_cut"));
        onAnswered(agent.session);
      }
    } finally {
      entry.busy = false;
      refresh();
    }
  });

  // ボタンの既定のキー起動も中央のガードを通す。補足欄の改行は入力欄に任せる。
  root.addEventListener("keydown", (event) => {
    if (event.target.closest("button") && (event.key === "Enter" || event.key === " ")) event.preventDefault();
  });
  function onKey(event, hit) {
    const { current, picks } = entry.draft;
    if (entry.busy) return false;
    if (hit?.act === "answer") choose(current, hit.index);
    else if (hit?.act === "write") note.focus();
    else if (event.key === "Backspace") {
      entry.draft.current = Math.max(0, current - 1);
      paint(); target().focus();
    } else if (event.key === "Enter" && questions[current]?.multi && event.target !== send) {
      entry.draft.current = nextQuestion(picks, current);
      paint(); target().focus();
    } else if (root.contains(event.target) && event.target.matches("button")
        && (event.key === "Enter" || event.key === " ")) event.target.click();
    else return false;
    return true;
  }
  paint();
  return { root, onKey, paint, target, get composing() { return composing; } };
}
