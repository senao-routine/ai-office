// R143-S2a: ボスの報告（左の 1 行・報告パネル）の純関数。DOM・通信・時刻・乱数に触らない（時刻はサーバーのまとめの at を使う）。
// 数の正本はサーバーの GET /api/boss/brief（counts）。「あなたの番」は画面の listGroups().turn をそのまま使う（並べ直さない）。
// 「終わった」は返事待ち（finished）だけの語＝ボスの行と報告だけが使う（M3 の「閉じた」と混ぜない・3 本の間の約束 3 節）。

/** パネルの各組に出す行の数（残りは「ほか N」）。 */
export const BOSS_LIST = 3;
/** 名前の字数（画面）。 */
export const BOSS_NAME_MAX = 14;
/** 1 人あたりの返事の提案の行の数・字数（サーバーの office_boss.PROPOSAL_MAX・PROPOSAL_CHARS と同じ）。 */
export const BOSS_PROPOSALS = 3;
export const BOSS_PROPOSAL_CHARS = 40;
/** 画面の入口（POST /api/boss/event の open の via＝サーバーの EVENTS の表と同じ語。端末の cli は officectl.sh の側）。 */
export const BOSS_VIA = Object.freeze(["row", "robot", "hash", "key", "notify"]);
/** 証拠の 3 クラスの並び（失敗 → 証拠なし → 証拠あり＝サーバーの EVIDENCE_CLASSES と同じ）。 */
export const BOSS_CLASSES = Object.freeze(["failed", "noProof", "proof"]);

const count = (v) => (Number.isInteger(v) && v >= 0 ? v : null);
const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
const list = (v) => (Array.isArray(v) ? v.filter((x) => x && typeof x === "object") : []);

/** まとめが使えるか（ok が真で counts がある＝warming・disabled・error・読めない返事は使えない）。 */
export function briefReady(brief) {
  return Boolean(brief && brief.ok === true && brief.counts && typeof brief.counts === "object");
}

/**
 * 左の 1 行の中身（数はサーバーの counts をそのまま）: { stopped, finished, quiet }。読めない数は null（画面は「—」）。
 * 「終わった」は finished.ok が偽なら null。quiet＝止まった 0 ∧ 終わった 0（画面は「いまは静かです」）。使えないまとめは null。
 */
export function bossRow(brief) {
  if (!briefReady(brief)) return null;
  const stopped = count(brief.counts.stopped);
  const finished = brief.finished?.ok === true ? count(brief.counts.finished) : null;
  return { stopped, finished, quiet: stopped === 0 && finished === 0 };
}

/** いちばん新しい「終わった／止まった」の時刻（epoch 秒・無ければ null）。止まった人は まとめの at − agoSec。 */
export function bossLatest(brief) {
  if (!briefReady(brief)) return null;
  let latest = null;
  const bump = (t) => { if (t !== null && (latest === null || t > latest)) latest = t; };
  for (const cls of BOSS_CLASSES) for (const item of list(brief.finished?.[cls])) bump(num(item.finishedAt));
  const at = num(brief.at);
  if (at !== null) for (const item of list(brief.stopped)) bump(num(item.agoSec) === null ? null : at - item.agoSec);
  return latest;
}

/** 未読か: 見た時刻 seenAt（epoch 秒・この端末だけ・無ければ null）より新しい「終わった／止まった」があるか。 */
export function bossUnread(brief, seenAt) {
  const latest = bossLatest(brief);
  if (latest === null) return false;
  return !(typeof seenAt === "number" && Number.isFinite(seenAt)) || latest > seenAt;
}

/** 名前を max 字で切る（越えたら末尾に「…」）。文字列でなければ空。 */
export function cutName(name, max = BOSS_NAME_MAX) {
  const s = typeof name === "string" ? name : "";
  const chars = Array.from(s);
  return chars.length <= max ? s : chars.slice(0, max - 1).join("") + "…";
}

/** 会話の id の頭（8 字）に当たる名簿の会話（ちょうど 1 人のときだけ・無ければ null）。 */
export function sessionForHead(head, sessions) {
  if (typeof head !== "string" || head.length < 8) return null;
  const hits = (Array.isArray(sessions) ? sessions : []).filter((s) => typeof s === "string" && s.startsWith(head));
  return hits.length === 1 ? hits[0] : null;
}

/** 1 人の返事の提案（サーバーの report.proposals[頭]）を形どおりに: [{text, rec}]（最大 3・40 字・文字列だけ）。 */
export function proposalsFor(report, head) {
  const raw = report?.proposals && typeof report.proposals === "object" ? report.proposals[head] : null;
  return list(raw).filter((p) => typeof p.text === "string" && p.text.trim()).slice(0, BOSS_PROPOSALS)
    .map((p) => ({ text: Array.from(p.text).slice(0, BOSS_PROPOSAL_CHARS).join(""), rec: p.rec === true }));
}

/**
 * 報告パネルの組み立て（純関数）。report＝GET /api/boss/report（無ければ brief）・turn＝画面の「あなたの番」（listGroups().turn
 * の並びのまま）。返す: { at, prose, turn, stopped, finished, quota, schedule, ai }。各組は { count, rows, more }（rows は BOSS_LIST まで）。
 * finished は { ok, count, classes: [{ key, count, rows, all, more }] }（行を持つクラスだけ・all は畳んだ残りも含む 5 人まで）。
 */
export function bossPanel(report, turn = [], { max = BOSS_LIST } = {}) {
  if (!briefReady(report)) return null;
  const c = report.counts;
  const turnRows = Array.isArray(turn) ? turn : [];
  const stopped = list(report.stopped);
  const fin = report.finished && typeof report.finished === "object" ? report.finished : {};
  const classes = [];
  for (const key of fin.ok === true ? BOSS_CLASSES : []) {     // 読めない「終わった」はクラスを並べない（0 と見せない）
    const all = list(fin[key]).map((item) => ({ ...item, name: cutName(item.name), proposals: proposalsFor(report, item.sidHead) }));
    const n = count(c[key]) ?? all.length;
    if (!all.length && !n) continue;
    classes.push({ key, count: n, rows: all.slice(0, max), all, more: Math.max(0, n - Math.min(max, all.length)) });
  }
  const stoppedCount = count(c.stopped);       // 名簿が読めない（null）は不明のまま＝0 人と言わない（画面は「—」）
  return {
    at: num(report.at),
    prose: (Array.isArray(report.prose) ? report.prose : []).filter((s) => typeof s === "string" && s),
    turn: { count: turnRows.length, rows: turnRows.slice(0, max), more: Math.max(0, turnRows.length - max) },
    stopped: { count: stoppedCount, rows: stopped.slice(0, max).map((s) => ({ ...s, name: cutName(s.name) })),
      more: stoppedCount === null ? 0 : Math.max(0, stoppedCount - Math.min(max, stopped.length)) },
    finished: { ok: fin.ok === true, count: fin.ok === true ? count(c.finished) : null, classes },
    quota: { claude: report.quota?.claude || null, codex: report.quota?.codex || null },
    schedule: report.schedule && typeof report.schedule.am === "string" ? report.schedule : null,
    ai: { run: report.ai?.enabled === true && report.ai?.available === true },
  };
}

/**
 * パネルの行ごとに押した先の会話（名簿の会話の id・引けなければ null）: { stopped: [...], finished: { [cls]: [...] } }。
 * 終わった人は名簿に居る（inRoster）ときだけ引く・頭が重なれば null（sessionForHead）。描き直しの鍵にも入れる＝名簿が後から
 * 届いた・名簿から消えた、のどちらでも押せる行が変わる。
 */
export function panelLinks(view, sessions) {
  const pick = (head) => sessionForHead(head, sessions);
  return {
    stopped: (view?.stopped?.rows || []).map((s) => pick(s.sidHead)),
    finished: Object.fromEntries((view?.finished?.classes || []).map((c) => [c.key, c.all.map((f) => (f.inRoster ? pick(f.sidHead) : null))])),
  };
}

/** URL の #boss（深いリンク）→ 入口の via: "#boss"＝hash・"#boss=notify"＝notify（通知の文から開くリンク）・ほかは null。 */
export function bossHash(hash) {
  if (hash === "#boss") return "hash";
  if (hash === "#boss=notify") return "notify";
  return null;
}

/** 経過の秒（まとめの at と出来事の時刻の差・負は 0）。どちらかが数でなければ null。 */
export function agoSeconds(at, then) {
  const a = num(at), t = num(then);
  return a === null || t === null ? null : Math.max(0, a - t);
}

// ── R143-S2b: AI なしの下書き（「あなたの番」の下の別枠）の純関数 ─────────────────────────────────────────────
// 下書きの正本はサーバーの GET /api/boss/drafts（返事の推しの行を固定の型に入れた文）。ここは形を検めて並べる・キーと数を決めるだけ。
// 送る関数はどこにも無い（入れる＝入力欄に置くだけ・送るのは人の送信ボタン）。

/** 下書きの事象（POST /api/boss/event の ev＝サーバーの office_boss.EVENTS の表と同じ語）。 */
export const BOSS_DRAFT_EVENTS = Object.freeze({ open: "draft-open", copy: "draft-copy", dismiss: "draft-dismiss", sent: "draft-sent" });
/** 左の枠に出す下書きの数（サーバーの office_boss.DRAFT_MAX と同じ）。 */
export const BOSS_DRAFT_MAX = 5;
/** 数える口の値の上限（サーバーの office_boss.DRAFT_RATIO_MAX・DRAFT_SECS_MAX と同じ）。 */
export const BOSS_DRAFT_RATIO_MAX = 10;
export const BOSS_DRAFT_SECS_MAX = 7 * 86400;
/** 名簿の最後の動き（generatedAt − age）が返事の終わり（finishedAt）よりこの秒を超えて後なら、会話はその返事のあとに動いた（見直し）。 */
export const BOSS_DRAFT_MOVED_SLACK = 60;
const DRAFT_ID = /^d_[0-9a-f]{16}$/;
const SESSION_ID = /^[A-Za-z0-9-]{8,64}$/;
const DRAFT_TEXT_MAX = 400;

/** 下書きの答えが使えるか（ok が真で drafts が配列＝warming・disabled・error・読めない返事は使えない）。 */
export function draftsReady(data) {
  return Boolean(data && data.ok === true && Array.isArray(data.drafts));
}

/**
 * 左の枠の行（純関数）: GET /api/boss/drafts の答え → [{ id, session, name, text, finishedAt, inRoster, listening, state }]（形の
 * 合う物だけ・最大 BOSS_DRAFT_MAX・並びはサーバーのまま）。hidden（この頁で見送った・送った・動いたのを見た id）は出さない。
 * 名前は 14 字で切る・文は切らない（全文を見せる＝送るのは人）。finishedAt は返事の終わり（秒・読めなければ null）。
 * state は opened・copied・new のどれか。
 */
export function draftRows(data, hidden = new Set()) {
  if (!draftsReady(data)) return [];
  const out = [];
  for (const d of list(data.drafts)) {
    if (typeof d.id !== "string" || !DRAFT_ID.test(d.id) || hidden.has(d.id)) continue;
    if (typeof d.session !== "string" || !SESSION_ID.test(d.session)) continue;
    if (typeof d.text !== "string" || !d.text.trim() || Array.from(d.text).length > DRAFT_TEXT_MAX) continue;
    out.push({ id: d.id, session: d.session, name: cutName(d.name), text: d.text, finishedAt: num(d.finishedAt),
      inRoster: d.inRoster === true, listening: d.listening === true,
      state: d.state === "opened" || d.state === "copied" ? d.state : "new" });
    if (out.length >= BOSS_DRAFT_MAX) break;
  }
  return out;
}

/**
 * 下書きの返事のあとに会話が動いたか（純関数・見直し）: d＝draftRows の行・m＝名簿の人（state・attention・ask・age＝最後の動きからの秒）・
 * at＝名簿を作った時刻（generatedAt・秒）。動いた＝いま作業中・あなたの番・掲示がある／名簿の最後の動き（at − age）が返事の終わり
 * （d.finishedAt）より BOSS_DRAFT_MOVED_SLACK 秒を超えて後（見ていない間に動いて止まった短いターンも）。名簿に居ない人（m が無い）・
 * 時刻が読めないときの時刻の比べは false（サーバーの次の取り寄せに任せる）。
 */
export function draftMoved(d, m, at) {
  if (!m) return false;
  if (m.attention || m.ask || m.state === "working") return true;
  const fin = num(d?.finishedAt), age = num(m.age), gen = num(at);
  return fin !== null && age !== null && gen !== null && gen > 0 && gen - age > fin + BOSS_DRAFT_MOVED_SLACK;
}

/**
 * この頁で隠している下書き（見送った・送った）のうち、取り寄せの後も隠す物（純関数・見直し）: hidden＝Map(id → 保存の返事が来た
 * ときの取り寄せの番号・返事待ちは null)・fetchNo＝その取り寄せを始めたときの番号 → 隠したままの Map。保存の返事の後に始めた
 * 取り寄せが来たら外す＝サーバーの状態に戻す（24 時間を過ぎて正当にまた出た下書きを、この頁だけ隠し続けない）。返事待ちの間と、
 * 返事より前に始めた取り寄せでは隠したまま。
 */
export function draftsStillHidden(hidden, fetchNo) {
  const out = new Map();
  for (const [id, settled] of hidden) if (settled === null || !(settled < fetchNo)) out.set(id, settled);
  return out;
}

/**
 * 送れたときに数える値（純関数・本文は返さない）: bound＝入れたときの控え { text0, openedAt }・text＝送った文・now＝送った時刻（秒）
 * → { edited（直したか）, ratio（送った字数 ÷ 入れた字数・小数 2 桁・0〜BOSS_DRAFT_RATIO_MAX）, secs（入れてから送るまでの秒・0〜7 日）}。
 */
export function sentNumbers(bound, text, now) {
  const before = String(bound?.text0 ?? "").trim(), after = String(text ?? "").trim();
  const a = Array.from(before).length, b = Array.from(after).length;
  const ratio = a ? Math.min(BOSS_DRAFT_RATIO_MAX, Math.round((b / a) * 100) / 100) : 0;
  const opened = num(bound?.openedAt), at = num(now);
  const secs = opened === null || at === null ? 0 : Math.min(BOSS_DRAFT_SECS_MAX, Math.max(0, Math.round(at - opened)));
  return { edited: before !== after, ratio, secs };
}
