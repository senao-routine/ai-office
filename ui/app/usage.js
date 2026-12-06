import { formatUsageReset, usageRows } from "/ui/core/usage.js";
import { el } from "/ui/hud/shell.js";
import { epochNow } from "/ui/platform/clock.js";

export function createUsageView(shell, T, lang) {
  const host = shell.querySelector("#app-usage-rows");
  const empty = shell.querySelector("#app-usage-empty");
  const badge = shell.querySelector("#app-tool-badge");
  let rows = [], asOf = 0;

  function drawRow(row) {
    const line = el("span", "app-usage-row");
    line.dataset.tool = row.tool;
    const summary = el("span", "app-usage-summary");
    summary.append(el("b", "", T(`board_vendor_${row.tool}`)), " ");
    line.append(summary);
    const multipleWarnings = row.windows.filter((w) => w.pct >= 80).length > 1;
    for (const [i, w] of row.windows.entries()) {
      const label = T(`app_usage_${w.kind}`);
      const warn = w.pct >= 80;
      const value = el("span", warn ? "app-usage-attention" : "", `${label} ${w.pct}%`);
      if (i) summary.append(T("app_usage_separator"));
      summary.append(value);
      const when = formatUsageReset(w.resetsAt, asOf, lang());
      if (when) value.title = T("app_usage_reset", when);
      if (warn) {
        let note = value.title;
        if (w.resetsAt && w.resetsAt <= asOf) note = T("app_usage_elapsed");
        else if (w.pct === 100) note = T("app_usage_unavailable", when);
        if (note) line.append(el("span", "app-usage-attention", multipleWarnings ? `${label} ${note}` : note));
      }
      if (w.kind === "week") {
        const track = el("span", "app-progress");
        track.setAttribute("aria-hidden", "true"); // 使用率は同じボタンの本文で読み上げる。
        const fill = el("i", warn ? "app-usage-attention" : "");
        fill.style.width = `${w.pct}%`;
        track.append(fill);
        line.append(track);
      }
    }
    if (row.windows.some((w) => w.stale)) line.append(el("span", "app-usage-age", T("app_usage_stale", row.staleMinutes)));
    return line;
  }

  function paint() {
    empty.hidden = rows.length > 0;
    host.replaceChildren(...rows.map(drawRow));
  }

  function paintBadge(tool) {
    const row = rows.find((r) => r.tool === tool);
    const week = row?.windows.find((w) => w.kind === "week");
    badge.classList.toggle("app-usage-attention", Boolean(week && week.pct >= 80));
    if (week) {
      const remaining = T("app_usage_left", 100 - week.pct);
      badge.title = week.stale ? `${remaining} · ${T("app_usage_stale", row.staleMinutes)}` : remaining;
    } else {
      badge.removeAttribute("title");
    }
  }

  return { paint, paintBadge, update(board) {
    asOf = epochNow() || board?.generatedAt || 0;
    rows = usageRows(board, asOf);
    paint();
  } };
}
