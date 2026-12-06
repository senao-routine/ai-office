// 部屋と今日の記録を画像にして、保存用のカードを開く。
import { isBot } from "/ui/core/kind.js";
import { todayFileName, todaySummary } from "/ui/core/today.js";
import { epochNow, frozen, localHour } from "/ui/platform/clock.js";
import { localDay } from "/ui/platform/room_calendar.js";
import { getDigest } from "/ui/platform/api.js";
import { el } from "/ui/hud/shell.js";
import { lang } from "/ui/hud/strings.js";
import { robotPortrait } from "/ui/cockpit/room.js";
import { drawTodayCard } from "/ui/hud/today_card.js";

export function bindTodayCard({ root, shell, q, T, DEMO, state, office, delivery }) {
  // R129 今日の 1 枚: 部屋のドット絵と今日の数を 1 枚の PNG に（名前は入らない）。見せてから保存する。デモは記録が無いので出さない
  const todayButton = q("#app-today");
  todayButton.hidden = DEMO;
  const seenKey = "aioffice.todayCard.seenDay";
  let viewed = "", checkedDay = "", checkedAt = -Infinity, pending = false, active = false;
  function setReady(ready) {
    todayButton.classList.toggle("is-ready", ready);
    todayButton.setAttribute("aria-label", T(ready ? "today_ready" : "today_btn"));
  }
  function seen(day) {
    try { return viewed === day || localStorage.getItem(seenKey) === day; }
    catch { return viewed === day; }
  }
  async function tick() {
    if (DEMO || frozen || state.disposed) return;
    const day = localDay(), now = epochNow();
    if (checkedDay !== day) { checkedDay = day; active = false; checkedAt = -Infinity; }
    if (localHour() < 18 || seen(day)) { setReady(false); return; }
    if (!active && !pending && now - checkedAt >= 60) {
      pending = true; checkedAt = now;
      try {
        const summary = todaySummary(await getDigest(null, day, 0));
        if (day === localDay() && day === summary.day) active = summary.available && summary.active;
      } catch { /* The next minute retries the digest. */ }
      finally { pending = false; }
    }
    if (!state.disposed) setReady(active && day === localDay() && localHour() >= 18 && !seen(day));
  }
  todayButton.addEventListener("click", openTodayCard);
  async function openTodayCard() {
    if (todayButton.disabled) return;
    todayButton.disabled = true;
    todayButton.textContent = T("today_making");
    try {
      const summary = todaySummary(await getDigest(null, null, 0), { bots: state.all.filter((a) => isBot(a)).length, colorOf: office.projectColor });
      const portrait = summary.lead && robotPortrait(summary.lead.kind, summary.lead.tint);
      const canvas = drawTodayCard(document.createElement("canvas"), { summary, portrait, room: office.snapshot(), T, lang: lang(), tokensFrom: root });
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
      if (!blob) throw new Error("PNG");
      if (state.disposed) return;
      showTodayCard(blob, todayFileName(summary.day));
      if (!frozen && summary.available && summary.day === localDay()) {
        viewed = summary.day;
        try { localStorage.setItem(seenKey, viewed); } catch { /* Keep the in-page record. */ }
        setReady(false);
      }
    } catch (err) {
      delivery.showToast(T("today_failed", err?.message || "?"), false);
    } finally {
      todayButton.disabled = false;
      todayButton.textContent = T("today_btn");
    }
  }
  function showTodayCard(blob, name) {
    closeTodayCard();
    const url = URL.createObjectURL(blob);
    const wrap = el("div", "app-today-card");
    wrap.id = "app-today-card";
    wrap.setAttribute("role", "dialog");
    wrap.setAttribute("aria-modal", "true");
    wrap.setAttribute("aria-label", T("today_btn"));
    const panel = el("div", "app-today-panel");
    const img = el("img", "app-today-img");
    img.src = url;
    img.alt = T("today_title");
    const acts = el("div", "app-today-acts");
    const save = el("a", "app-today-save", T("today_save"));
    save.href = url;
    save.download = name;
    const close = el("button", "app-today-close", T("today_close"));
    close.type = "button";
    close.addEventListener("click", closeTodayCard);
    wrap.addEventListener("click", (event) => { if (event.target === wrap) closeTodayCard(); });
    acts.append(save, close);
    panel.append(img, el("p", "app-today-note", T("today_note")), acts);
    wrap.append(panel);
    wrap._url = url;
    shell.append(wrap);
    window.addEventListener("keydown", onTodayKey, true);
    save.focus();
  }
  function onTodayKey(event) {
    if (event.key !== "Escape" || !q("#app-today-card")) return;
    event.stopPropagation();
    closeTodayCard();
  }
  function closeTodayCard() {
    const open = q("#app-today-card");
    if (!open) return;
    URL.revokeObjectURL(open._url);
    open.remove();
    window.removeEventListener("keydown", onTodayKey, true);
    todayButton.focus();
  }

  return { close: closeTodayCard, tick };
}
