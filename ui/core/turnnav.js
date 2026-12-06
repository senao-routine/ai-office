// R142-S1-A1a: 「あなたの番」をキーで渡り歩く決まり（純関数・DOM も時計も読まない＝時刻は引数で受ける）。
// 並びの正本は listGroups().turn（attentionQueue で並べ済み）。ここは並べ済みの配列を受けるだけで、自分では並べない
// （「あなたの番」の定義を 4 つ目に増やさない）。キーの決まりは「数字＝答え・J／K＝人」（art-direction §14.1）。
// 使う側: 明るい画面（ui/app/index.js の onKey・答えた後の次へ）と ❗トレイ（ui/hud/tray.js＝cockpit・3D・台帳）。

/** 答えてから次の番へ進むまでの長さ（「回答済み」を一瞬見せてから進む）。明るい画面とトレイが同じ値を読む。 */
export const ANSWER_ADVANCE_MS = 700;
/** カードが出てから（要求が替わってから）数字を受けるまでの長さ（押し間違いの手当て②＝S1-A1b・S1-A2 が使う）。 */
export const SETTLE_MS = 400;
// 許可のカードの数字キー（S1-A2）の決まりはこのファイルの末尾（permissionAsk・allowPresses・armedFresh・offerMisallow）。

const row = (act, keys, reserved = false) => Object.freeze({ act, keys: Object.freeze(keys), reserved });

/**
 * キーの割り当ての表（1 つのキーは 1 つの行にだけ載る＝表の試験が衝突を見る）。
 * 数字は選んでいる会話のカードの答え（選択肢の順）・J／K は人・`/` は一覧の検索。
 * reserved の行（b＝ボスの報告・d＝下書きの枠・x＝見送る）は R143 が使う予約で、今は何も起こさない。
 */
export const KEY_TABLE = Object.freeze([
  row("next", ["j", "J"]),                                          // あなたの番の次の人
  row("prev", ["k", "K"]),                                          // 前の人
  row("search", ["/"]),                                             // 一覧の検索
  row("answer", ["1", "2", "3", "4", "5", "6", "7", "8", "9"]),     // カードの答え（S1-A1b・S1-A2）
  row("refuse", ["n", "N"]),                                        // 許可しない・計画の差し戻し（S1-A1b・S1-A2）
  row("write", ["w", "W"]),                                         // 自由に書く（S1-B の補足・S1-A2 の許可のカードは入力欄へ）
  row("boss", ["b", "B"], true),                                    // ボスの報告（R143・予約）
  row("drafts", ["d", "D"], true),                                  // ボスの下書きの枠（R143・予約）
  row("skip", ["x", "X"], true),                                    // 見送る（R143・予約）
]);

const BY_KEY = new Map(KEY_TABLE.flatMap((r) => r.keys.map((k) => [k, r])));

/**
 * キー（KeyboardEvent.key）を表の行に引く。返すのは { act, reserved, index? }（index は数字の 0 始まり＝選択肢の順）。
 * 表に無いキー・⌘／Ctrl／Option を押しながらのキー（ブラウザと OS の近道）は null。Shift は許す（J と j は同じ）。
 */
export function keyFor(key, { meta = false, ctrl = false, alt = false } = {}) {
  if (meta || ctrl || alt || typeof key !== "string") return null;
  const hit = BY_KEY.get(key);
  if (!hit) return null;
  return hit.act === "answer" ? { act: hit.act, reserved: hit.reserved, index: Number(key) - 1 }
    : { act: hit.act, reserved: hit.reserved };
}

/**
 * J／K: 並べ済みの番 order（セッションの列）の中で、current の次（delta=1）・前（delta=-1）の人。端は回る（トレイの巡回と同じ）。
 * current が番に居なければ J は先頭・K は末尾。番が空・動く先が current 自身（番が 1 人だけ）なら null（動かない）。
 */
export function stepTurn(order, current, delta) {
  const list = Array.isArray(order) ? order : [];
  if (!list.length || (delta !== 1 && delta !== -1)) return null;
  const at = list.indexOf(current);
  const to = at < 0 ? (delta > 0 ? 0 : list.length - 1) : (at + delta + list.length) % list.length;
  return list[to] === current ? null : list[to];
}

/**
 * 答えた後に進む先: 答えた人 answered の後ろに並ぶ、まだ答えていない人（skip に無い人）。後ろに残りが無ければ前へ回る。
 * 答えた人が今の番 order から消えていたら（サーバーが先に片付けた）、答えた時の並び before の位置から数える。
 * どちらにも次が無ければ、今の番で答えていない先頭（後から来た人）。誰も残っていなければ null（動かさない）。
 */
export function nextAfterAnswer(order, answered, { before = [], skip = [] } = {}) {
  const now = Array.isArray(order) ? order : [];
  const done = skip instanceof Set ? skip : new Set(Array.isArray(skip) ? skip : []);
  const open = (s) => s !== answered && !done.has(s) && now.includes(s);
  const base = now.includes(answered) ? now : Array.isArray(before) && before.includes(answered) ? before : now;
  const at = base.indexOf(answered);
  const ring = at < 0 ? base : [...base.slice(at + 1), ...base.slice(0, at)];
  return ring.find(open) ?? now.find(open) ?? null;
}

/**
 * 答えた後の「自動で次へ」を止める理由（奪わない・止まる決まり）。無ければ null＝進めてよい。
 *   frozen  固定時刻（golden・スモークの決まった手順）では進めない
 *   moved   本人が J／K・クリック・検索でもう動かした＝奪わない（今のトレイの決まりと同じ）
 *   typing  入力欄にフォーカスがある（書き始めた文の続きが別の会話の欄に入るのを防ぐ）
 *   draft   下書きがある
 *   press   押している間（R136）
 *   overlay シート・モーダル・覆う面が開いている／中央が会話を出していない（R136）
 * typing 以降は進めずに「次の番 N 件［見る］」を出す（holdShowsNext）。frozen と moved は何も出さない。
 */
export function advanceHold({ frozen = false, moved = false, typing = false, draft = false, pressing = false, overlay = false } = {}) {
  if (frozen) return "frozen";
  if (moved) return "moved";
  if (typing) return "typing";
  if (draft) return "draft";
  if (pressing) return "press";
  if (overlay) return "overlay";
  return null;
}

/** 止まった理由のうち、カードに「次の番 N 件［見る］」を出すもの。 */
export function holdShowsNext(reason) {
  return reason === "typing" || reason === "draft" || reason === "press" || reason === "overlay";
}

/**
 * 静止の判定: since（カードが出た・要求が替わった時刻）から ms 以上たったか。時刻はどちらも引数（同じ時計のミリ秒）。
 * since か now が数でなければ静止していないと見なす（安全側＝数字を受けない）。
 */
export function settled(since, now, ms = SETTLE_MS) {
  return Number.isFinite(since) && Number.isFinite(now) && now - since >= ms;
}

/** 掲示で単一選択を確認する。Accept only a confirmed single-choice question. */
export function singleChoiceAsk(ask) {
  if (ask?.tool !== "AskUserQuestion" || ask.kind !== "question") return false;
  const { qn, multi, questions } = ask;
  if ((qn !== undefined && qn !== 1) || (multi !== undefined && multi !== 0)) return false;
  if (questions === undefined) return qn === 1 && multi === 0;
  return Array.isArray(questions) && questions.length === 1 && questions[0]?.multi === 0;
}

// ── R142-S1-A2: 許可のカードの数字キー（本人の裁定 2026-11-20＝全部 1 キー・種類が分からない掲示だけ 1 を 2 回・⚙ で「危ない種類は 2 回」「オフ」）──
/** 2 回押しの 2 回目を受ける長さ（1 回目から 5 秒以内）。 */
export const ARM_MS = 5000;
/** 数字キーで通した許可のうち、「取り違えた」をいつも出すのは最初のこの回数まで（危ない種類と種類が分からない許可は回数に依らず出す）。 */
export const MISALLOW_FIRST = 20;

/** 数字キーの対象にする許可の掲示か: 種類が permission・計画の承認（ExitPlanMode）でない・askId がある（askId に縛れない掲示は対象にしない）。 */
export function permissionAsk(ask) {
  return ask?.kind === "permission" && ask.tool !== "ExitPlanMode" && typeof ask.askId === "string" && ask.askId !== "";
}

/**
 * 許可のカードで `1` を何回押せば通るか（0＝数字キーでは通さない）。段は掲示の ask.level をそのまま読む（画面で危険を判定し直さない）。
 *   mode（⚙「数字キーで許可」）: "all"＝全部 1 キー（既定）・"danger2"＝危ない種類は 2 回・"off" と表に無い値＝0
 *   level: remote・review＝1 ／ mac（危ない種類）＝1（danger2 なら 2）／ unjudged・段が無い・表に無い値＝2（種類が分からない）
 */
export function allowPresses(level, mode) {
  if (mode !== "all" && mode !== "danger2") return 0;
  if (level === "remote" || level === "review") return 1;
  if (level === "mac") return mode === "danger2" ? 2 : 1;
  return 2;
}

/** 2 回押しの 2 回目として受けるか: 1 回目の時刻 armedAt から ms 以内（両端を含む）。時刻はどちらも引数（同じ時計のミリ秒）・数でなければ受けない。 */
export function armedFresh(armedAt, now, ms = ARM_MS) {
  return Number.isFinite(armedAt) && Number.isFinite(now) && now >= armedAt && now - armedAt <= ms;
}

/** 数字キーで許可した後に「取り違えた」を出すか: 段が remote・review でない許可（危ない種類・種類が分からない）はいつも・
 *  ほかは数字キーで通した回数 count（今回を含む 1 始まり）が最初の MISALLOW_FIRST 回のうちだけ。 */
export function offerMisallow(level, count) {
  if (level !== "remote" && level !== "review") return true;
  return Number.isInteger(count) && count >= 1 && count <= MISALLOW_FIRST;
}
