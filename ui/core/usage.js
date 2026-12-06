// status_board の実測枠だけを、道具・窓の順にそろえる。時刻はすべて Unix 秒。
export function usageRows(board, now = board?.generatedAt) {
  if (!Array.isArray(board?.providers)) return [];
  const boardAge = Math.max(0, now - board.generatedAt) || 0;
  const rows = [];
  for (const tool of ["claude", "codex"]) {
    const pr = board.providers.find((p) => p?.id === tool);
    if (!pr || (pr.status && !["ok", "stale"].includes(pr.status))) continue;
    const sub = pr.subscription;
    const age = tool === "claude" && Number.isFinite(sub?.staleSec)
      ? boardAge + sub.staleSec
      : tool === "codex" && Number.isFinite(pr.sourceMtime) ? now - pr.sourceMtime : boardAge;
    const stale = pr.status === "stale" || age >= 900;
    const windows = [];
    const codexLimits = [pr, pr.secondary];
    for (const [kind, minutes, key] of [["5h", 300, "fiveHour"], ["week", 10080, "sevenDay"]]) {
      const limit = tool === "claude" ? sub?.[key]
        : codexLimits.find((w) => w?.windowMinutes === minutes && Number.isFinite(w.usedPercent));
      const used = tool === "claude" ? limit?.pct : limit?.usedPercent;
      if (!Number.isFinite(used)) continue;
      let pct = Math.round(Math.max(0, Math.min(100, used)));
      // 表示の丸めだけで注意や利用停止の境目を越えないようにする。
      if ((pct === 80 || pct === 100) && used < pct) pct--;
      windows.push({ kind, pct, resetsAt: limit.resetsAt > 0 && Number.isFinite(limit.resetsAt)
        ? limit.resetsAt : null, stale });
    }
    if (!windows.length) continue;
    const row = { tool, windows };
    if (pr.plan) row.plan = pr.plan;
    if (stale && age >= 900) row.staleMinutes = Math.floor(age / 60);
    rows.push(row);
  }
  return rows;
}

export function formatUsageReset(resetsAt, now, locale) {
  if (!Number.isFinite(resetsAt) || !(resetsAt > now) || !(now > 0)) return "";
  const seconds = resetsAt - now;
  if (seconds < 86400) {
    const relative = new Intl.RelativeTimeFormat(locale);
    return seconds < 3600 ? relative.format(Math.ceil(seconds / 60), "minute")
      : relative.format(Math.round(seconds / 3600), "hour");
  }
  const date = new Date(resetsAt * 1000);
  if (!Number.isFinite(date.getTime())) return "";
  const weekday = date.toLocaleDateString(locale, { weekday: "short" });
  return `${weekday} ${date.getHours()}:${String(date.getMinutes()).padStart(2, "0")}`;
}
