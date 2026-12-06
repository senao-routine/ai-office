// R129 今日の 1 枚（2026-11-14）: その日のダイジェスト（GET /api/digest?since=0）から、人に見せてよい数だけを取り出す。
// 会話の識別子は色の解決にだけ使う。カードには数・種類・色だけを渡す。
// 純関数（DOM・通信・時刻・乱数に触らない＝ui/core の掟）。描くのは ui/hud/today_card.js。

import { robotKind, ROBOT_COLORS } from "./robot.js";

const VENDORS = ["claude", "codex", "openclaw"];
const count = (v) => (Number.isFinite(v) && v > 0 ? Math.floor(v) : 0);

/**
 * @param digest office_timeline.digest_json の返り値（sessions・totals・day・available）
 * @param {{ bots?: number, colorOf?: (sid: string) => string }} extra 今いる Bot の数（Bot は時間軸に入らない＝ダイジェストに居ない・R126）
 * @returns {{ day: string, sessions: number, vendors: Record<string, number>, bots: number, commits: number,
 *   answered: number, activeHours: number, tools: number, available: boolean, active: boolean, tested: number|null,
 *   lead: {kind: string, hours: number, tint: string}|null }}
 */
export function todaySummary(digest, { bots = 0, colorOf } = {}) {
  const sessions = Array.isArray(digest?.sessions) ? digest.sessions : [];
  const totals = digest?.totals && typeof digest.totals === "object" ? digest.totals : {};
  const vendors = { claude: 0, codex: 0, openclaw: 0, other: 0 };
  for (const s of sessions) vendors[VENDORS.includes(s?.vendor) ? s.vendor : "other"] += 1;
  const tools = totals.tools && typeof totals.tools === "object"
    ? Object.values(totals.tools).reduce((sum, n) => sum + count(n), 0) : 0;
  const minutes = Number.isFinite(totals.activeMin) && totals.activeMin > 0 ? totals.activeMin : 0;
  let lead = null;
  for (const s of sessions) {
    if (Number.isFinite(s?.activeMin) && s.activeMin > (lead?.activeMin ?? 0)) lead = s;
  }
  const tested = Number.isInteger(totals.testsPassed) && totals.testsPassed >= 0 ? totals.testsPassed : null;
  // A digest can include a session that spent the whole day waiting.
  const active = minutes > 0 || tools > 0 || [totals.commits, totals.asksAnswered, totals.hires,
    totals.tasksDone, totals.turnsCompleted, tested].some((n) => count(n) > 0);
  const tint = lead && colorOf?.(lead.sid);
  const kind = robotKind(lead?.vendor);
  return {
    active, tested,
    lead: lead ? { kind, hours: Math.round(lead.activeMin / 6) / 10,
      tint: typeof tint === "string" && /^#[0-9a-f]{6}$/i.test(tint) ? tint : ROBOT_COLORS[kind] } : null,
    day: typeof digest?.day === "string" && /^\d{4}-\d{2}-\d{2}$/.test(digest.day) ? digest.day : "",
    sessions: sessions.length,
    vendors,
    bots: count(bots),
    commits: count(totals.commits),
    answered: count(totals.asksAnswered),
    activeHours: Math.round(minutes / 6) / 10,
    tools,
    available: Boolean(digest?.available),
  };
}

/** 保存するファイルの名前（日付だけ＝名前やプロジェクトを入れない） */
export const todayFileName = (day) => `ai-office-${/^\d{4}-\d{2}-\d{2}$/.test(String(day)) ? day : "today"}.png`;
