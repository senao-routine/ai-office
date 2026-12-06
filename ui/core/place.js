// R144-M3-S2b-1 場所の札（読み取りだけ・正本= docs/session-identity.md 14 節・計画 3.3.3・3.4.2）。
// GET /api/term/verdict の答え → 見出しの場所の札と 1 行（理由＋次の一手）の文言の鍵。純関数（DOM・通信・時刻・乱数に触らない）。
// 画面に出すのは 1 行の理由と 1 つの次の一手だけ。理由コードは 5 つの言い方（待てば通る・別の所で動いている・確かめられない・
// 設定・版で閉じている・数の上限）に束ねる。「閉じた」（R2-7）は一覧に無い**かつ** answer=free のときだけ（片方では送信欄を隠さない）。
// 答えが読めない形は何も出さない（拒否は判定だけ・表示は保つ）。

export const PLACE_ANSWERS = ["free", "here", "hosted", "elsewhere", "unknown"];
export const PLACE_WHERE = ["tmux", "gui", "room", "bg", "exec", "app_shell", "other"];
export const PLACE_REASONS = ["dup", "unknown_kind", "not_listed_yet", "starting_elsewhere", "stopping", "registry_only",
  "bg_live", "query", "shape"];
/** 理由コードの 5 つの言い方（計画 3.3.3）。 */
export const PLACE_BUNDLES = ["wait", "elsewhere", "unknown", "setting", "limit"];
const WAIT = new Set(["busy", "waiting", "draft", "not_listed_yet", "pending", "reopening", "stopping", "still_listed"]);
const SETTING = new Set(["replace_off", "flag_blocked_version", "cannot_reproduce", "skip_permissions_window", "place_unavailable"]);
const LIMIT = new Set(["too_many"]);

/** 答えと理由コード → 5 つの言い方のどれか。 */
export function bundleOf(answer, code) {
  if (answer === "elsewhere") return "elsewhere";
  if (WAIT.has(code)) return "wait";
  if (SETTING.has(code)) return "setting";
  if (LIMIT.has(code)) return "limit";
  return "unknown";
}

const NONE = Object.freeze({ tag: null, bundle: null, reason: null, next: null, ended: false });

/**
 * 判定の答え v（{answer, where, reason, …}）→ { tag, bundle, reason, next, ended }（文言の鍵・null は出さない）。
 * listed＝その会話が一覧（左の列）にあるか。here・hosted は札だけ（外で動いていない）・elsewhere は札と 1 行・
 * unknown は 1 行だけ（場所が分からない＝札を出さない）・free は一覧に無いときだけ「閉じた」（一覧にあるうちは何も言わない）。
 */
export function placeView(v, { listed = true } = {}) {
  if (!v || typeof v !== "object" || !PLACE_ANSWERS.includes(v.answer)) return NONE;
  if (v.answer === "here") return { ...NONE, tag: "place_here" };
  if (v.answer === "hosted") return { ...NONE, tag: "place_hosted" };
  if (v.answer === "elsewhere") {
    if (!PLACE_WHERE.includes(v.where)) return NONE;
    return { tag: `place_${v.where}`, bundle: "elsewhere", reason: `place_why_${v.where}`, next: `place_next_${v.where}`, ended: false };
  }
  if (v.answer === "unknown") {
    if (!PLACE_REASONS.includes(v.reason)) return NONE;
    return { tag: null, bundle: bundleOf("unknown", v.reason), reason: `place_why_${v.reason}`, next: `place_next_${v.reason}`, ended: false };
  }
  return listed ? NONE : { tag: "place_ended", bundle: null, reason: "place_why_ended", next: "place_next_ended", ended: true };
}

/** placeView が返しうる文言の鍵の全部（辞書の ja／en にそろっているかを試験が見る）。 */
export function placeKeys() {
  const keys = new Set(["place_here", "place_hosted", "place_ended", "place_why_ended", "place_next_ended", "place_next"]);
  for (const w of PLACE_WHERE) for (const k of [`place_${w}`, `place_why_${w}`, `place_next_${w}`]) keys.add(k);
  for (const r of PLACE_REASONS) for (const k of [`place_why_${r}`, `place_next_${r}`]) keys.add(k);
  for (const b of PLACE_BUNDLES) keys.add(`place_bundle_${b}`);
  return [...keys].sort();
}
