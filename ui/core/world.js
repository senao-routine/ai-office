// ──────────────────────────────────────────────────────────────
// 純ロジック層。DOM も window も fetch も乱数も時刻も触らない。
//
//   ui/core/**     = ここ。node --test でそのままテストできる（ブラウザ不要）
//   ui/platform/** = ブラウザに触る層（fetch・localStorage・rAF・window）
//   ui/iso, ui/pixel = 見た目（presentation・互いに独立）
//
// 掟: この層に document / window / fetch / Math.random / Date.now を書かない。
//     tools/js_layer_lint.py が機械で落とす。
// ──────────────────────────────────────────────────────────────

import { activityKind, archetypeFor } from "./archetype.js";
import { DEFAULT_SPEC } from "./layout_specs.js";

/** 席の数。使われないスロットは机ごと描かない＝空席を作らないための上限。 */
export const DESK_SLOTS = 12;
export const QUEUE_SLOTS = 12;  // R70: 机12台ぶん＝❗が大量でも2列×6で整列（ユーザーFB）
export const MEETING_SLOTS = 5;
export const LOUNGE_SLOTS = 3;

/**
 * サーバーの office_json を UI が使う world に落とす。
 * roster[] があればそれを使い、無ければ employees[] から素朴に作る（後方互換）。
 */
export function buildWorld(office) {
  if (!office || typeof office !== "object") return emptyWorld();
  const raw = Array.isArray(office.roster) && office.roster.length
    ? office.roster
    : (Array.isArray(office.employees) ? office.employees : []).map(fromEmployee);

  const agents = triageSort(raw.map((row) => {
    const { wait: value, ...fields } = row;
    const wait = cleanWait(value);
    return wait ? { ...fields, wait } : fields;
  })).map((p) => ({
    id: p.projectId || p.session || "",
    session: p.session || "",
    projectKey: projectKey(p),
    projectName: p.name || p.dept || p.disp || "",
    // R85-1: /rename のセッション名が最優先（disp/採番はサーバー側で無改変のまま）
    name: p.title || p.disp || p.name || p.dept || "",
    role: p.role || "",
    ...(Object.hasOwn(p, "arch") ? { arch: p.arch } : {}),
    ...(p.color ? { color: p.color } : {}),
    dept: p.dept || "",
    crew: Number(p.crew) || 1,
    state: p.state || "idle",
    kind: p.kind || "idle",
    zone: zoneOf(p),
    ...(p.wait ? { wait: p.wait } : {}),
    activity: activityText(p),
    verb: p.verb || "", target: p.target || "",
    attention: needsAttention(p),
    approvalMin: Number(p.approvalMin) || 0,
    question: p.question || "",
    stuckTool: p.stuckTool || "",
    questionOptions: Array.isArray(p.questionOptions) ? p.questionOptions : [],
    pending: Boolean(p.pending),
    // R86-D: いま指示を受け取れるか（Stop hookの待機が生きているか）。
    // 旧server（未搬送）は undefined → true 扱い＝根拠なく「届かない」と脅さない。
    listening: p.listening !== false,
    // R86-H: PermissionRequest フックが「いま聞いていること」を掲示していれば、その事実。
    // {tool, kind} は中継にも載る（本文=title は Mac の外へ出さない）。
    ask: (p.ask && typeof p.ask === "object") ? p.ask : null,
    minions: Number(p.minions) || 0,
    age: Number(p.age) || 0,
    external: p.external || null,
    // R98: ベンダー（claude / codex / openclaw / bot / other）。リプレイの世界にも要る＝ここで正規化する。
    vendor: vendorOf(p),
    roomVendor: p.vendor ?? "",
    sessions: Array.isArray(p.sessions) ? p.sessions : [],
    feed: Array.isArray(p.feed) ? p.feed : [],
    work: p.work || null,
    // R98: 証拠（直近 24h の hook 記録・server の evidence_for）。無ければ null＝台帳は「—」。
    evidence: (p.evidence && typeof p.evidence === "object" && typeof p.evidence.kind === "string")
      ? { kind: p.evidence.kind, ago: Math.max(0, Number(p.evidence.ago) || 0) } : null,
  }));
  for (const a of agents) a.arch = archetypeFor(a);   // R80.7: 職業アーキタイプ
  // R86-I: 識別記号は「名前の頭」でなく「区別がつく末尾」から作る（同一プロジェクトの
  // 並走セッションが全部同じ1文字になっていた実データへの対処）。
  const labels = assignLabels(agents);
  for (const a of agents) {
    const l = labels.get(a.id) || {};
    a.badge = l.badge || "?";
    a.shortName = l.short || a.name;
  }

  const seats = assignSeats(agents);
  return {
    officeName: office.officeName || "",
    lang: office.lang || "ja",
    generatedAt: Number(office.generatedAt) || 0,
    growth: office.growth || null,
    setup: (office.setup && typeof office.setup === "object") ? office.setup : null,
    agents,
    seats,
    // R86-K: 席にあぶれた人の立ち位置（13体目から。無ければ空Map＝従来と完全に同じ）
    overflow: assignOverflow(agents, seats),
    counts: countByZone(agents),
    tasks: office.tasks || { pending: 0, inProgress: 0, completed: 0 },
    // R86-I: 「今日のオフィス」の実数（件数のみ・本文は載らない）
    today: (office.today && typeof office.today === "object") ? office.today : null,
    history: Array.isArray(office.history) ? office.history : [],
    // R85-3: PC機能パリティ＝スマホだけが読んでいた搬送済みデータをPCへも通す
    actions: (office.actions && typeof office.actions === "object") ? office.actions : null,
    relay: (office.relay && typeof office.relay === "object") ? office.relay : null,
    launchable: Array.isArray(office.launchable) ? office.launchable : [],
    // R86-A: アバター粒度（ヘッダー文言の分岐用。旧serverは未搬送=project）
    avatarMode: office.avatarMode === "session" ? "session" : "project",
  };
}

function emptyWorld() {
  return {
    officeName: "", lang: "ja", generatedAt: 0,
    setup: null,
    agents: [], seats: new Map(), overflow: new Map(), history: [],
    counts: { desk: 0, wait: 0, meeting: 0, queue: 0, lounge: 0, external: 0, attention: 0 },
    tasks: { pending: 0, inProgress: 0, completed: 0 }, today: null,
    relay: null, launchable: [], avatarMode: "project",
  };
}

/** projects[] が無い古いサーバー向けの後方互換（1セッション＝1件のまま扱う）。 */
function fromEmployee(e) {
  return { ...e, projectId: e.session, name: e.dept, crew: 1, sessions: [] };
}

/**
 * ターミナルの生ログ断片を「人間が読む1文」へ整える純関数（R53提案#1）。
 * - マークダウン残骸（バッククォート・強調）を除去
 * - パスらしきトークンは basename だけに（「やること/…_20260731.md」→ファイル名）
 * - 閉じられていない開き括弧以降（サーバー側の文字数切りで途切れた断片）をカット
 * - max 文字で省略（既定60）
 */
/**
 * ベンダー名を 5 語に正規化する（claude / codex / openclaw / bot / other）。
 * 未搬送なら external の有無で決める（外部連携＝OpenClaw・それ以外は Claude）。
 */
const VENDORS = ["claude", "codex", "openclaw", "bot"];

export function vendorOf(p) {
  const direct = String(p?.vendor || "").toLowerCase();
  if (VENDORS.includes(direct)) return direct;
  // 旧来の見分け方も残す（scene3d が使っていた順）＝ここで既定値を返すと 3D が Codex を
  // Claude として描いてしまう（別モデルレビュー）。
  const brief = Array.isArray(p?.sessions)
    ? p.sessions.find((s) => s && s.session === p.session) : null;
  const fromBrief = String(brief?.vendor || p?.source || p?.external?.provider || "").toLowerCase();
  if (VENDORS.includes(fromBrief)) return fromBrief;
  if (p?.external) return "openclaw";
  if (typeof p?.session === "string" && p.session.startsWith("cx-")) return "codex";
  return direct ? "other" : "claude";
}

export function tidyActivity(s, max = 60) {
  let t = String(s ?? "").replace(/[`*]+/g, "");
  // 見出し/引用のマークダウン記号（実データで「指示待ち # 🎬 …」が出た＝R54自己レビュー）
  t = t.replace(/(^|\s)[#>]{1,3}\s+/g, "$1");
  // パス→basename（スラッシュ区切り2要素以上・URLは触らない）
  t = t.replace(/(^|[\s（(「\[])((?:[^\s／/（）()「」\[\]]+\/){1,}[^\s（）()「」\[\]]+)/g,
    (m, pre, path) => path.includes("://") ? m : pre + path.split("/").pop());
  // 対応の取れない開き括弧＝途切れ断片。最初の「余り開き括弧」の位置で切る
  for (const [o, c] of [["（", "）"], ["(", ")"], ["「", "」"], ["[", "]"]]) {
    let depth = 0;
    let firstOpen = -1;
    for (let i = 0; i < t.length; i++) {
      if (t[i] === o) {
        if (depth === 0) firstOpen = i;
        depth += 1;
      } else if (t[i] === c) {
        depth = Math.max(0, depth - 1);
        if (depth === 0) firstOpen = -1;
      }
    }
    if (depth > 0 && firstOpen >= 0) t = t.slice(0, firstOpen);
  }
  t = t.replace(/\s+/g, " ").trim();
  if ([...t].length > max) t = [...t].slice(0, max - 1).join("").trimEnd() + "…";
  return t;
}

/** 名札の下に出す1行。「何をしているか」が常に見えていること（吹き出しは演出、これは事実）。 */
export function activityText(p) {
  if (!p) return "";
  return tidyActivity([p.verb, p.target].filter(Boolean).join(" ").trim());
}

// ── R60: 「今何してます?」の一言要約（一覧=要約・シート=詳細 の二層化） ──
// ターミナル語をそのまま貼らず、人間が読むカテゴリ一言に畳む。判定は決定論ルール
// （LLM呼び出しなし＝プライバシー/速度/決定論の掟）。core層なので文言はlang引数分岐
//（strings.jsはiso層＝coreからimportできない。agoStrと同じ流儀）。
const GLOSS = {
  test: { ja: "🧪 テストを実行中", en: "🧪 Running tests" },
  ship: { ja: "📦 変更をコミット/反映中", en: "📦 Shipping changes" },
  build: { ja: "🔧 ビルド/セットアップ中", en: "🔧 Building & setup" },
  code: { ja: "✍️ コードを編集中", en: "✍️ Writing code" },
  docs: { ja: "📝 ドキュメントを執筆中", en: "📝 Writing docs" },
  write: { ja: "📝 文章を執筆中", en: "📝 Writing" },
  research: { ja: "🔎 調査・読み込み中", en: "🔎 Researching" },
  think: { ja: "🤔 次の一手を考え中", en: "🤔 Thinking it through" },
  report: { ja: "✅ 結果を報告中", en: "✅ Reporting results" },
  run: { ja: "⚙️ 処理を実行中", en: "⚙️ Running a task" },
  waiting: { ja: "⏳ 次の指示を待っています", en: "⏳ Waiting for input" },
  resting: { ja: "☕ ひと休み中", en: "☕ Taking a break" },
};

/** 日本語（ひらがな・カタカナ・漢字・半角カナ）を1文字でも含むか。real-data-readonly-04 の切り分けに使う。 */
const hasJapanese = (s) => /[぀-ヿ㐀-鿿ｦ-ﾟ]/.test(s);

/**
 * エージェントの「今何してます?」一言。優先順:
 * ①work.now（タスク管理由来＝既に人間語の作業名）を最優先
 * ②verb×対象のパターンでカテゴリ判定（ja/enどちらのverbでも判定できる）
 * ③どれにも当たらなければ tidy 済みの生1行（従来表示）へフォールバック
 * 生のコマンド/パスはシート（詳細面）だけに出す、が使い分けの掟。
 * R106-21: ③のフォールバックは、UIが日本語でも raw（verb×target）が英語そのままだと
 * 翻訳されずに台帳へ混じって見えた（real-data-readonly-04）。日本語の文字が1つも無ければ
 * 生のまま出さず、既知の定型（作業中/指示待ち）へ倒す（UI が英語のとき・raw に日本語が
 * 混じっているときは、従来どおり raw をそのまま出す＝実データの情報を無言で消さない）。
 */
export function activityGloss(a, lang = "ja") {
  if (!a) return "";
  const L = (key) => (GLOSS[key] ? GLOSS[key][lang === "en" ? "en" : "ja"] : "");
  const now = Array.isArray(a.work?.now) ? a.work.now.find((s) => s && s.trim()) : "";
  if (now) return "📋 " + tidyActivity(now, 42);
  const kind = activityKind(a);
  if (kind) return L(kind);
  const fallback = a.state === "working" ? L("run") : L("waiting");
  const raw = `${String(a.verb || "").trim()} ${a.target || ""}`.trim();
  const tidied = tidyActivity(raw, 42);
  if (!tidied) return fallback;
  if (lang !== "en" && !hasJapanese(tidied)) return fallback;
  return tidied;
}

/** ❗＝承認まち or 未回答の質問。UIの最優先表示の判定はここ1箇所に集約する。 */
export function needsAttention(employee) {
  if (!employee) return false;
  if (typeof employee.attention === "boolean") return employee.attention;
  return Number(employee.approvalMin) > 0 || Boolean(employee.question);
}

/**
 * R86-D/E: 「送っても即座には届かない」相手か（📴 を出す唯一の条件）。
 *
 * ★working は除外する。受信待機の心拍は Stop hook の待機ループ中しか打たないので、
 * **ターンが走っている＝稼働中のセッションは必ず listening:false になる**。だが作業中の
 * セッションは「ターン終了直後に届く」＝設計どおりの高速パスなので、ここに 📴 を出すと
 * 忙しい社員全員に嘘の警告が付く（実測で発覚）。本当に警告すべきは、待機が切れていて
 * かつ動いてもいない相手＝人間が触るまで届かないセッション。
 * listening 未搬送（旧server）は undefined → 警告しない（根拠なく脅さない）。
 */
export function isMuted(agent) {
  if (!agent || agent.listening !== false) return false;
  // R86-H: 承認フックが待っている＝いま直接届く（Stop hook は動いていないが別の口が開いている）
  if (agent.ask) return false;
  // ★R86-G: ❗中は working でも「ターン終了直後に届く高速パス」ではない。
  // 権限ダイアログや AskUserQuestion で止まっているセッションは**ターンが終わらない**ので
  // Stop hook が起動せず、人間がターミナルを触るまで無期限に届かない（実測: 60秒不達→
  // ターミナルで承認した2秒後に到達）。しかもブロック中は必ず state:"working" なので、
  // working を一律に除外していると **❗が立ってから最初の164秒＝いちばん必要な瞬間だけ
  // 警告が消える**（実測で構造的に確認）。❗が立っているなら working でも警告する。
  return agent.state !== "working" || needsAttention(agent);
}

/**
 * どのゾーンに居るべきか。場所＝状態という設計の中心。
 * external(OpenClaw等) は別Macの稼働体なので専用区画から動かさない。
 */
// ── R96-B: 配達状態は一語彙・回答後は時間で正直化・名札密度は共通定数 ──────────────
/** 回答後の状態。tray は「回答済み」を出しっぱなしにせず、時間で正直化する（Mac とスマホ共通）。 */
export const ANSWER_SLOW_SEC = 60;
export const ANSWER_UNCONFIRMED_SEC = 180;   // hook の FRESH(300s) より前＝再回答が「新しい回答」として効く
export function answerOutcome(answeredAt, now) {
  if (!Number.isFinite(answeredAt) || !Number.isFinite(now)) return "";
  const age = Math.max(0, now - answeredAt);
  return age >= ANSWER_UNCONFIRMED_SEC ? "unconfirmed" : age >= ANSWER_SLOW_SEC ? "slow" : "waiting";
}

/** 配達状態の 1 enum: offline > stalled > pending > saved > live。Mac もスマホもこの語彙だけで描く。 */
export const DELIVERY_STATES = Object.freeze(["live", "saved", "pending", "stalled", "offline"]);
export function deliveryState(agent, { offline = false, stalled = false } = {}) {
  if (offline) return "offline";
  if (stalled) return "stalled";
  if (agent && agent.pending) return "pending";
  if (isMuted(agent)) return "saved";
  return "live";
}

/** 名札を全員に出す上限（超えたら二段マーカーへ）。デスクトップ 12・狭い画面 6（旧 PWA の値）を 1 か所に。 */
export function labelDensityMax(viewportWidth) {
  return Number(viewportWidth) >= 1000 ? 12 : 6;
}

/** Only the documented display fields cross into the room, including on old or relayed rows. */
export function cleanWait(value) {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  if (value.k === "idle") return { k: "idle" };
  if (value.k === "quota") return { k: "quota" };
  if (value.k !== "turn") return null;
  const wait = { k: "turn" };
  if (Number.isInteger(value.n) && value.n >= 1 && value.n <= 99) wait.n = value.n;
  if (typeof value.lane === "string" && /^[a-z0-9][a-z0-9-]{0,23}$/.test(value.lane)) wait.lane = value.lane;
  return wait;
}

export const deskViewZone = (zone) => zone === "wait" ? "desk" : zone;

/** 3D と帯には待機場所がない。席表・台帳・再生にも同じ区分を渡す。 */
export function deskViewAgent(agent) {
  // 設置時にも席数に合わせて再計算するので、休憩・会議より優先した待ちの根拠を残す。
  return agent.zone === "wait" ? { ...agent, zone: deskViewZone(agent.zone) } : agent;
}

export function deskViewWorld(world) {
  if (!world) return world;
  const agents = world.agents.map(deskViewAgent);
  const counts = { ...world.counts, desk: world.counts.desk + world.counts.wait, wait: 0 };
  return { ...world, agents, counts, deskView: true };
}

export function zoneOf(employee) {
  if (!employee) return "desk";
  if (employee.external) return "external";
  if (needsAttention(employee)) return "queue";       // あなたの席の前に並ぶ
  const wait = employee.vendor !== "bot" && cleanWait(employee.wait);
  if (wait?.k === "turn" || wait?.k === "quota") return "wait";
  if (employee.state === "resting") return "lounge";
  if (Number(employee.minions) > 0 && employee.state !== "resting") return "meeting";
  return wait ? "wait" : "desk";
}

/** 表示順＝トリアージ順。❗→稼働→待機→休憩→external。 */
const ZONE_ORDER = { queue: 0, desk: 1, wait: 1, meeting: 1, lounge: 3, external: 4 };
export function triageSort(employees) {
  const list = Array.isArray(employees) ? [...employees] : [];
  return list.sort((a, b) => {
    const za = ZONE_ORDER[zoneOf(a)] ?? 9;
    const zb = ZONE_ORDER[zoneOf(b)] ?? 9;
    if (za !== zb) return za - zb;
    const sa = a.state === "working" ? 0 : a.state === "waiting" ? 1 : 2;
    const sb = b.state === "working" ? 0 : b.state === "waiting" ? 1 : 2;
    if (sa !== sb) return sa - sb;
    return (Number(a.age) || 0) - (Number(b.age) || 0);
  });
}

/**
 * cwd を正規化してプロジェクトを識別。未搬送の場合は既存の識別子へ縮退する。
 */
export function projectKey(a) {
  if (a.projectKey) return a.projectKey;
  const cwd = typeof a.cwd === "string" ? a.cwd.normalize("NFC").replace(/\/+$/, "") || (a.cwd ? "/" : "") : "";
  return cwd ? `cwd:${cwd}` : `id:${a.projectId || a.id || a.session || ""}`;
}

/** Project first, then seats. Two consecutive anchors are the two sides of a pod.
 * Multi-session projects get whole pods first; spare half-pods remain usable when
 * there are more projects than islands. Sorting makes collisions input-order independent.
 */
export function assignSeats(agents, slots = DESK_SLOTS) {
  const seats = new Map();
  if (!Number.isFinite(slots) || slots < 1) return seats;
  slots = Math.floor(slots);
  const size = DEFAULT_SPEC.desks.seatsPerPod, pods = Math.ceil(slots / size);
  const groups = new Map(), taken = new Set(), owned = new Set();
  for (const a of Array.isArray(agents) ? agents : []) {
    if (!a || deskViewZone(zoneOf(a)) !== "desk") continue;
    const key = projectKey(a);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(a);
  }
  const cmp = (a, b) => a < b ? -1 : a > b ? 1 : 0;
  const ordered = [...groups].sort(([ka, a], [kb, b]) =>
    Number(b.length > 1) - Number(a.length > 1) || cmp(ka, kb));
  const pending = [];
  for (const [key, members] of ordered) {
    const sorted = [...members].sort((a, b) => cmp(String(a.id || a.session || ""), String(b.id || b.session || "")));
    const want = stableIndex(key, pods);
    let next = 0;
    for (let i = 0; i < pods && next < sorted.length; i++) {
      const pod = (want + i) % pods;
      if (owned.has(pod)) continue;
      owned.add(pod);
      for (let j = 0; j < size && next < sorted.length; j++) {
        const slot = pod * size + j;
        if (slot >= slots) break;
        seats.set(sorted[next++].id, slot); taken.add(slot);
      }
    }
    pending.push(...sorted.slice(next));
  }
  for (const a of pending) {
    const want = stableIndex(projectKey(a), pods) * size;
    for (let i = 0; i < slots; i++) {
      const slot = (want + i) % slots;
      if (taken.has(slot)) continue;
      seats.set(a.id, slot); taken.add(slot); break;
    }
  }
  return seats;
}

/**
 * R86-K: 机が尽きたセッションの立ち位置。
 *
 * 実測（2026-08-30）: 机は12席しかなく、**13体目からは既存の席に重ねて描かれていた**
 * （描画側の `index % list.length` フォールバック）＝椅子1脚に2体が同居する絵になる。
 * 20体で8体が誰かの中に居た。席にあぶれた人には「立ち作業」の場所を配る。
 * spare は待機列の空きスロット数（そこも尽きたら描画側の従来フォールバックへ）。
 */
export function assignOverflow(agents, seats, spare = QUEUE_SLOTS) {
  const out = new Map();
  const list = Array.isArray(agents) ? agents : [];
  let next = list.filter((a) => zoneOf(a) === "queue").length;   // 実際の待機列の後ろから
  for (const a of list) {
    if (!a || deskViewZone(zoneOf(a)) !== "desk") continue;
    if (seats && seats.has(a.id)) continue;
    if (next >= spare) break;
    out.set(a.id, next);
    next += 1;
  }
  return out;
}

/**
 * R59: 休憩スポットの分散割当。「全員が同じラウンジに溜まる」のを避けるため、
 * id のハッシュで希望スポットを決め、衝突時だけ線形に空きを探す（assignSeats と同じ流儀・
 * 乱数も時刻も使わない決定論）。spots は nav.js の REST_SPOTS（area/容量は配列が表す）。
 * 戻り値: Map(agentId → spots のindex)。あふれたら希望位置に重なって座る（従来より悪化しない）。
 */
/**
 * R70: 会議の部屋分散。複数プロジェクトが同時に会議中のとき
 * 「いちばん空いている部屋」を選んで散らす（assignRestSpots と同じ流儀・決定論）。
 * rooms = {meet: 席数, meet2: 席数, ...}（office.js の meetingAnchorsByRoom から導出）。
 *
 * R74: reserve = 予備室のキー配列。**主要室を先に全部使い切ってから**でないと
 * 選ばれない（ユーザー仕様「会議に使われるのは3室」＝2席しかない第3会議室は予備）。
 * これが無いと4室へ散らばり、主要室が空いているのに小部屋へ入る絵になる。
 *
 * 戻り値: Map(agentId → {room, seat})。seat は部屋内の席index（あふれは最終席に重なる）。
 */
export function assignMeetingRooms(agents, rooms, reserve) {
  const out = new Map();
  const keys = Object.keys(rooms || {});
  if (!keys.length) return out;
  const late = new Set(Array.isArray(reserve) ? reserve : []);
  // 段= [主要室, 予備室]。空の段は作らない（全部予備指定なら予備だけの1段になる）
  const tiers = [keys.filter((k) => !late.has(k)), keys.filter((k) => late.has(k))]
    .filter((t) => t.length);
  const used = new Map(keys.map((k) => [k, 0]));
  const meeting = (Array.isArray(agents) ? agents : []).filter((a) => zoneOf(a) === "meeting");
  meeting.forEach((a, i) => {
    const id = a.id || a.session || "";
    let pick = null;
    for (const tier of tiers) {
      const start = (stableIndex(id, tier.length) + i) % tier.length;
      for (let step = 0; step < tier.length; step++) {
        const cand = tier[(start + step) % tier.length];
        if (used.get(cand) >= rooms[cand]) continue;            // 満席
        if (pick === null || used.get(cand) < used.get(pick)) pick = cand;  // 最空き
      }
      if (pick !== null) break;                                 // 上の段で決まれば下は見ない
    }
    if (pick === null) pick = keys[stableIndex(id, keys.length)]; // 全室満席→重ねる（悪化させない）
    const seat = Math.min(used.get(pick), rooms[pick] - 1);
    used.set(pick, used.get(pick) + 1);
    out.set(a.id, { room: pick, seat });
  });
  return out;
}

export function assignRestSpots(agents, spots) {
  const out = new Map();
  if (!Array.isArray(spots) || !spots.length) return out;
  // エリア（=席のグループ）を初出順に組む
  const areas = [];
  const areaOf = new Map();
  spots.forEach((s, i) => {
    const key = (s && s.area) || "";
    if (!areaOf.has(key)) { areaOf.set(key, areas.length); areas.push([]); }
    areas[areaOf.get(key)].push(i);
  });
  const taken = new Set();
  const used = areas.map(() => 0);
  const resting = (Array.isArray(agents) ? agents : []).filter((a) => zoneOf(a) === "lounge");
  resting.forEach((a, i) => {
    const id = a.id || a.session || "";
    // R62: 「いちばん空いているエリア」を選ぶ＝1箇所に溜まらない（ハッシュ希望席だけだと
    // 偏りがそのまま固まる＝ユーザーFB「手前のソファに常駐しまくり」の原因）。
    // 同数タイは (ハッシュ + 並び順) を起点に走査してずらす＝決定論のまま散る。
    const start = (stableIndex(id, areas.length) + i) % areas.length;
    let pick = -1;
    for (let k = 0; k < areas.length; k++) {
      const ai = (start + k) % areas.length;
      if (used[ai] >= areas[ai].length) continue;          // 満席のエリアは飛ばす
      if (pick < 0 || used[ai] < used[pick]) pick = ai;
    }
    if (pick < 0) {                                        // 全席満席＝希望位置に重なる
      out.set(a.id, stableIndex(id, spots.length));
      return;
    }
    const seats = areas[pick];
    const want = stableIndex(id, seats.length);
    let idx = -1;
    for (let k = 0; k < seats.length; k++) {
      const cand = seats[(want + k) % seats.length];
      if (!taken.has(cand)) { idx = cand; break; }
    }
    if (idx < 0) idx = seats[want];
    taken.add(idx);
    used[pick] += 1;
    out.set(a.id, idx);
  });
  return out;
}

/** 文字列 → [0,n) の安定した整数（FNV-1a）。乱数を使わないので毎回同じ。 */
export function stableIndex(str, n) {
  if (!n) return 0;
  let h = 2166136261 >>> 0;
  const s = String(str ?? "");
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619) >>> 0;
  }
  return h % n;
}

export function countByZone(agents) {
  const out = { desk: 0, wait: 0, meeting: 0, queue: 0, lounge: 0, external: 0, attention: 0 };
  for (const a of Array.isArray(agents) ? agents : []) {
    const z = zoneOf(a);
    if (z in out) out[z] += 1;
    if (needsAttention(a)) out.attention += 1;
  }
  return out;
}

/** 承認まちがこの分数を超えたら質問より先頭へ昇格（飢餓防止）。 */
export const STARVE_MIN = 15;

/**
 * ❗の一覧（トリアージ順）。質問優先→承認まちは待たせた時間が長い順。
 * ただし STARVE_MIN 分を超えた承認まちは質問より先頭へ昇格する
 * （質問が続く限り承認まちが永遠にトレイへ出ない「飢餓」を防ぐ・R50提案3）。
 */
export function attentionQueue(agents) {
  const rank = (a) => {
    if (!a.question && (Number(a.approvalMin) || 0) >= STARVE_MIN) return 0;  // 昇格
    return a.question ? 1 : 2;
  };
  return (Array.isArray(agents) ? agents : []).filter(needsAttention).sort((a, b) => {
    const ra = rank(a);
    const rb = rank(b);
    if (ra !== rb) return ra - rb;
    return (Number(b.approvalMin) || 0) - (Number(a.approvalMin) || 0);
  });
}

/** ❗トレイに出す最優先の1件（attentionQueue の先頭）。 */
export function topAttention(agents) {
  return attentionQueue(agents)[0] || null;
}

/**
 * 前回worldとの差分から「配達の手応え」を検出する純関数（R53.2）。
 * woke     = 📨投函済みが消えた（hookが配達しエージェントが受け取った）
 * answered = ❗が解消した（回答が実セッションに反映された）
 * 新規出現エージェントは対象外（初回データで誤発火しない）。
 */
/**
 * R86-G: 投函したのに**動いていない**相手を返す（1相手につき1回だけ知らせるための純関数）。
 * 「押した→静かに何も起きない」が今回のユーザー報告の体験そのものだったので、
 * UIが黙らないようにする。sent: Map(session -> 投函時刻[mono秒])、notified: Set(session)。
 * 条件: 投函から holdSec 経っても ❗ が消えず、かつ届いていない（isMuted）相手。
 */
export function stalledSends(sent, agents, now, notified, holdSec = 90) {
  const out = [];
  if (!sent || !Array.isArray(agents)) return out;
  for (const [session, at] of sent) {
    if (notified && notified.has(session)) continue;
    if (!(now - at >= holdSec)) continue;
    const a = agents.find((x) => x && x.session === session);
    if (!a || !needsAttention(a) || !isMuted(a)) continue;
    out.push({ session, name: a.name || session, min: Math.max(1, Math.round((now - at) / 60)) });
  }
  return out;
}

export function deliveryTransitions(prevAgents, agents) {
  const prev = new Map((Array.isArray(prevAgents) ? prevAgents : [])
    .map((a) => [a.session, a]));
  const out = [];
  for (const a of (Array.isArray(agents) ? agents : [])) {
    const p = prev.get(a.session);
    if (!p) continue;
    if (p.pending && !a.pending) {
      out.push({ session: a.session, name: a.name, kind: "woke" });
    } else if (p.attention && !a.attention) {
      out.push({ session: a.session, name: a.name, kind: "answered" });
    }
  }
  return out;
}

/** 経過秒 → 短い相対表示。DOMにも時刻にも触らない純関数（呼び側が generatedAt 基準で秒を渡す）。 */
export function agoStr(seconds, lang = "ja") {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  if (s < 90) return lang === "en" ? "now" : "たった今";
  const m = Math.round(s / 60);
  if (m < 60) return lang === "en" ? `${m}m ago` : `${m}分前`;
  const h = Math.round(m / 60);
  if (h < 48) return lang === "en" ? `${h}h ago` : `${h}時間前`;
  const d = Math.round(h / 24);
  return lang === "en" ? `${d}d ago` : `${d}日前`;
}

/** office_json → 「意味」のダンプ。両スタイルがこの1関数を使うので dumpWorld() は必ず一致する。 */
export function summarizeWorld(office) {
  if (!office || typeof office !== "object") return null;
  const w = buildWorld(office);
  return {
    officeName: w.officeName,
    lang: w.lang,
    counts: office.counts ?? null,
    zones: w.counts,
    agents: w.agents.map((a) => ({
      id: a.id,
      session: a.session,
      disp: a.name,
      crew: a.crew,
      state: a.state,
      zone: a.zone,
      seat: w.seats.has(a.id) ? w.seats.get(a.id) : null,
      attention: a.attention,
      pending: a.pending,
      minions: a.minions,
      external: a.external,
    })),
  };
}

// ── R86-I: 「どのロボが誰か」を一目で分ける短い名前とバッジ ────────────────
// 実データで詰んでいた形（2026-08-28実測・9セッション）:
//   制作本部(works) / 制作本部(works) 3号 / …5号 / …6号 / …7号 / …8号
// ①1文字モノグラムが**全部「制」**＝識別記号として機能しない
// ②3D名札は12文字で切るので「制作本部(works) 7…」＝**区別がつく部分だけが消える**
// どちらも「名前の頭」を使っていたのが原因。区別がつくのは**末尾**（号・フォルダ名）。
const SEQ_PATTERNS = [
  /^(.+?)[\s　]+[#＃]?(\d{1,3})号$/,     // 「制作本部(works) 7号」
  /^(.+?)[\s　]+[#＃](\d{1,3})$/,        // 「works #7」
];
const NAME_SPLIT = /[()（）/／_|｜]|\s+-\s+|[·・]/;

/** 名前を「基部」と「連番」に割る（連番は号/#が付いているときだけ＝"GLM5.3" を割らない）。 */
function splitSeq(name) {
  for (const re of SEQ_PATTERNS) {
    const m = re.exec(name);
    if (m) return { base: m[1].trim(), seq: String(Number(m[2])) };
  }
  return { base: name, seq: "" };
}

/** 区別がつく末尾トークンを拾う（"制作本部(works)"→"works"／"20260714 - ai-office"→"ai-office"）。 */
function tailToken(base) {
  const parts = String(base).split(NAME_SPLIT).map((s) => s.trim()).filter(Boolean);
  for (let i = parts.length - 1; i >= 0; i--) {
    if (!/^\d{4,10}$/.test(parts[i])) return parts[i];   // 日付だけのトークンは飛ばす
  }
  return parts[parts.length - 1] || String(base);
}

const clip = (s, n) => {
  const a = [...String(s)];
  return a.length <= n ? a.join("") : a.slice(0, n - 1).join("") + "…";
};

/** 3D の名札とタブの頭文字をそろえる（「制作本部(works)」の識別名は works）。 */
export function labelParts(name) {
  const { base, seq } = splitSeq(String(name || "").trim());
  const tail = tailToken(base);
  // 頭文字は最初の「文字」（かな・漢字・英字）。日付で始まる名前（「20261116 説明アニメApp」）が「2」になり、
  // あなたの番の番号（1・2・3）と見分けが付かなかった（本番の実データ 2026-11-19）。文字が無ければ今までどおり先頭の 1 字
  const norm = tail.normalize("NFC");
  const letter = (norm.match(/\p{L}/u) || base.normalize("NFC").match(/\p{L}/u) || [])[0];
  const [initial] = (letter || [...norm][0] || "?").toUpperCase();
  return { seq, tail, initial };
}

/**
 * 全員ぶんの { short, badge } を一度に決める（衝突を見て割るので個別には決められない）。
 * 決定則は id 昇順で安定＝ポーリングのたびに記号が入れ替わらない。
 */
export function assignLabels(agents) {
  const out = new Map();
  const list = (Array.isArray(agents) ? agents : []).filter(Boolean)
    .slice().sort((a, b) => String(a.id || "").localeCompare(String(b.id || "")));

  const rows = list.map((a) => {
    const full = String(a.name || a.dept || a.session || "?");
    const { seq, tail, initial } = labelParts(full);
    return { a, full, seq, tail, initial, short: clip(seq ? `${tail} ${seq}` : tail, 14) };
  });

  // 短縮名が衝突したら、その組だけフルネームへ戻す（別人が同じ名前に見えるのが最悪）
  const shortCount = new Map();
  for (const r of rows) shortCount.set(r.short, (shortCount.get(r.short) || 0) + 1);
  for (const r of rows) if (shortCount.get(r.short) > 1) r.short = clip(r.full, 18);

  // バッジ: 連番があれば数字（＝並走セッションが一目で分かる）、無ければ末尾トークンの頭文字。
  // 取られていたら2文字→3文字と伸ばし、それでも駄目なら連番を振る。
  const taken = new Set();
  for (const r of rows) {
    const cands = [];
    if (r.seq) cands.push(r.seq);
    const t = [...r.tail];
    if (t.length) {
      cands.push(r.initial);
      if (t.length > 1) cands.push((t[0] + t[1]).toUpperCase());
      if (t.length > 2) cands.push((t[0] + t[1] + t[2]).toUpperCase());
    }
    let badge = cands.find((c) => c && !taken.has(c));
    if (!badge) {
      let i = 1;
      while (taken.has(String(i))) i += 1;
      badge = String(i);
    }
    taken.add(badge);
    out.set(r.a.id, { short: r.short, badge });
  }
  return out;
}
